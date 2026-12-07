"""Local file importers. Every importer returns a :class:`BookDocument`."""

from __future__ import annotations

from pathlib import Path

from ..document import BookDocument, strip_distribution_boilerplate
from .epub import DRMProtectedError, import_epub
from .pdf import import_pdf
from .textfile import import_docx, import_txt

SUPPORTED = {".epub", ".pdf", ".txt", ".docx", ".md"}


def import_file(path: str | Path, ocr: bool = False) -> BookDocument:
    return strip_distribution_boilerplate(_import(Path(path), ocr))


def _import(p: Path, ocr: bool) -> BookDocument:
    ext = p.suffix.lower()
    if ext == ".epub":
        return import_epub(p)
    if ext == ".pdf":
        return import_pdf(p, ocr=ocr)
    if ext in (".txt", ".md"):
        return import_txt(p)
    if ext == ".docx":
        return import_docx(p)
    raise ValueError(f"Unsupported file type: {ext}. Supported: {', '.join(sorted(SUPPORTED))}")


__all__ = ["import_file", "DRMProtectedError", "SUPPORTED"]
