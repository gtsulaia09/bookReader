"""Static title card (cover + book/chapter text) and MP4 assembly for YouTube."""

from __future__ import annotations

import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from ..storage import Store
from . import ffmpeg

W, H = 1280, 720
FONT_CANDIDATES = {
    "serif": ["/System/Library/Fonts/Supplemental/PTSerif.ttc", "/System/Library/Fonts/Supplemental/Georgia.ttf",
              "/System/Library/Fonts/Supplemental/Times New Roman.ttf"],
    "sans": ["/System/Library/Fonts/Supplemental/PTSans.ttc", "/System/Library/Fonts/Supplemental/Arial.ttf",
             "/System/Library/Fonts/Helvetica.ttc"],
}


def _font(kind: str, size: int, index: int = 0) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in FONT_CANDIDATES[kind]:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size, index=index)
            except OSError:
                continue
    return ImageFont.load_default()


def _fit(draw: ImageDraw.ImageDraw, text: str, kind: str, start: int, min_size: int, width: int, max_lines: int,
         bold: bool = False) -> tuple[ImageFont.ImageFont, list[str]]:
    for size in range(start, min_size - 1, -2):
        font = _font(kind, size, 1 if bold else 0)
        chars = max(8, int(width / (size * 0.5)))
        lines = textwrap.wrap(text, chars)
        while lines and max(draw.textlength(l, font=font) for l in lines) > width and chars > 8:
            chars -= 2
            lines = textwrap.wrap(text, chars)
        if len(lines) <= max_lines:
            return font, lines
    font = _font(kind, min_size, 1 if bold else 0)
    lines = textwrap.wrap(text, max(8, int(width / (min_size * 0.5))))[:max_lines]
    return font, lines


def render_card(out: Path, *, cover: Path | None, book_title: str, author: str, chapter_label: str,
                chapter_title: str) -> Path:
    img = Image.new("RGB", (W, H), (22, 24, 28))
    cov = None
    if cover and cover.exists():
        try:
            cov = Image.open(cover).convert("RGB")
        except OSError:
            cov = None
    if cov is not None:
        bg = cov.resize((W, int(W * cov.height / cov.width))).crop((0, 0, W, H)).filter(ImageFilter.GaussianBlur(40))
        img = Image.blend(bg, Image.new("RGB", (W, H), (14, 15, 18)), 0.78)
        ch_h = H - 120
        cw = int(ch_h * cov.width / cov.height)
        if cw > 470:
            cw, ch_h = 470, int(470 * cov.height / cov.width)
        thumb = cov.resize((cw, ch_h), Image.LANCZOS)
        img.paste(thumb, (70, (H - ch_h) // 2))
        x0 = 70 + cw + 70
    else:
        x0 = 110
    d = ImageDraw.Draw(img)
    width = W - x0 - 80
    ink, muted, accent = (240, 236, 228), (170, 166, 158), (214, 178, 110)
    y = 150
    f, lines = _fit(d, book_title, "serif", 54, 30, width, 3, bold=True)
    for l in lines:
        d.text((x0, y), l, font=f, fill=ink)
        y += int(f.size * 1.2)
    y += 10
    fa = _font("sans", 28)
    d.text((x0, y), author, font=fa, fill=muted)
    y += 80
    d.line((x0, y, x0 + 80, y), fill=accent, width=3)
    y += 30
    fl = _font("sans", 26, 1)
    d.text((x0, y), chapter_label.upper(), font=fl, fill=accent)
    y += 48
    f2, lines2 = _fit(d, chapter_title, "serif", 44, 26, width, 3)
    for l in lines2:
        d.text((x0, y), l, font=f2, fill=ink)
        y += int(f2.size * 1.25)
    d.text((x0, H - 70), "Аудиокнига", font=_font("sans", 22), fill=muted)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, "PNG")
    return out


def chapter_video(store: Store, chapter_id: int) -> Path:
    ch = store.chapter(chapter_id)
    assert ch
    if ch["audio_status"] != "done" or not Path(ch["audio_path"]).exists():
        raise RuntimeError("Generate the chapter audio before the video.")
    book = store.book(ch["book_id"])
    assert book
    num = store.chapter_number(ch)
    bdir = store.book_dir(book["id"])
    card = render_card(bdir / "video" / f"card-{num:03d}.png",
                       cover=Path(book["cover_path"]) if book["cover_path"] else None,
                       book_title=book["title_ru"] or book["title"], author=book["author_ru"] or book["author"],
                       chapter_label=f"{num:02d} / {len(store.chapters(book['id'], selected_only=True)):02d}",
                       chapter_title=ch["title_ru"] or ch["title"])
    audio = Path(ch["audio_path"])
    out = bdir / "video" / f"{audio.stem}.mp4"
    if ch["video_path"] and Path(ch["video_path"]).exists() and Path(ch["video_path"]) != out:
        Path(ch["video_path"]).unlink()
    ffmpeg.make_video(card, audio, out)
    store.update_chapter(chapter_id, video_status="done", video_path=str(out))
    return out
