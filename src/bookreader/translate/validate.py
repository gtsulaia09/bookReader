"""Automated translation checks.

These catch mechanical failures (missing, repeated, untranslated, truncated or
meta-commentary output). They cannot prove that a translation is accurate;
the UI says so and routes flagged paragraphs to human review.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

_LATIN = re.compile(r"[A-Za-z]")
_CYR = re.compile(r"[А-Яа-яЁё]")
_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯]")
_META = re.compile(
    r"(^|\n)\s*(вот (мой |ваш )?перевод|перевод:|translation:|here is the translation|примечание переводчика|"
    r"note:|я перевёл|я перевел|as an ai|как ии|\(перевод\)|\*\*перевод\*\*)", re.I)
_DIGITS = re.compile(r"\d+")
_TERMINAL = re.compile(r"[.!?…:;»\"”’)\]—–*]\s*$")


_morph = None
_WORD = re.compile(r"(?<![\w-])[а-яё]{4,}(?![\w-])")


def unknown_russian_words(text: str, allowed: set[str] | None = None) -> list[str]:
    """Lower-case words missing from the OpenCorpora dictionary: usually invented words or typos
    ("кряхтял", "окрыпляла"). Names are capitalised and skipped. Empty if pymorphy3 is unavailable."""
    global _morph
    if _morph is None:
        try:
            import pymorphy3

            _morph = pymorphy3.MorphAnalyzer()
        except Exception:  # noqa: BLE001 - optional check
            _morph = False
    if not _morph:
        return []
    allowed_low = {w.lower() for a in allowed or () for w in a.split()}
    out: list[str] = []
    for w in _WORD.findall(text):
        if w in allowed_low or w in out:
            continue
        if not _morph.word_is_known(w) and not _morph.word_is_known(w.replace("ё", "е")):
            out.append(w)
    return out


def _letters(s: str) -> int:
    return len(re.findall(r"[^\W\d_]", s))


def latin_share(text: str, allowed: set[str] | None = None) -> float:
    t = text
    for w in allowed or ():
        t = t.replace(w, "")
    letters = _letters(t)
    return len(_LATIN.findall(t)) / letters if letters else 0.0


def check_paragraph(source: str, translation: str, *, kind: str = "p", latin_ok: set[str] | None = None,
                    glossary: list[dict[str, Any]] | None = None) -> list[str]:
    flags: list[str] = []
    src = source.strip()
    tr = translation.strip()
    if not tr:
        return ["missing"]
    if _LATIN.search(src) and not _CYR.search(tr) and _letters(src) > 3:
        flags.append("untranslated")
    elif latin_share(tr, latin_ok) > 0.25 and _letters(tr) > 20:
        flags.append("english-left")
    if _CJK.search(tr):
        flags.append("foreign-script")
    for w in unknown_russian_words(tr, {g["translation"] for g in glossary or [] if g.get("translation")})[:3]:
        flags.append(f"spelling:{w}")
    ratio = len(tr) / max(1, len(src))
    if len(src) > 60 and ratio < 0.55:
        flags.append("too-short")
    if len(src) > 60 and ratio > 2.3:
        flags.append("too-long")
    if _META.search(tr):
        flags.append("meta-text")
    src_nums = Counter(n for n in _DIGITS.findall(src) if len(n) >= 2)
    tr_nums = Counter(_DIGITS.findall(tr))
    if any(tr_nums[n] < c for n, c in src_nums.items()):
        # numbers may legitimately become words ("1887" -> "тысяча восемьсот..."), so only a soft flag
        flags.append("number-changed")
    if kind == "p" and _TERMINAL.search(src) and not _TERMINAL.search(tr) and len(tr) > 40:
        flags.append("truncated")
    sents = [s.strip().lower() for s in re.split(r"(?<=[.!?…])\s+", tr) if len(s.strip()) > 25]
    if sents and max(Counter(sents).values()) >= 3:
        flags.append("repetition")
    for g in glossary or []:
        term, ru = g["term"], g["translation"]
        if not ru or len(term) < 3:
            continue
        if re.search(rf"\b{re.escape(term)}\b", src) and not _stem_in(ru, tr):
            flags.append(f"name:{term}")
    return flags


def _stem_in(ru: str, text: str) -> bool:
    """Russian inflects names ("Элинор" -> "Элинор", "Томаса"): compare stems, word by word."""
    low = text.lower()
    for word in ru.lower().split():
        stem = word[: max(3, len(word) - 2)] if len(word) > 4 else word
        if stem not in low:
            return False
    return True


def check_chapter(paragraphs: list[dict[str, Any]], glossary: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    latin_ok = {g["translation"] for g in glossary or [] if _LATIN.search(g["translation"] or "")}
    per: dict[int, list[str]] = {}
    seen: dict[str, int] = {}
    for p in paragraphs:
        flags = check_paragraph(p["source"], p["translation"], kind=p.get("kind", "p"), latin_ok=latin_ok,
                                glossary=glossary)
        key = re.sub(r"\W+", "", p["translation"].lower())
        src_key = re.sub(r"\W+", "", p["source"].lower())
        if len(key) > 40:
            if key in seen and seen[key] != hash(src_key):
                flags.append("duplicate")
            seen[key] = hash(src_key)
        per[p["id"]] = flags
    total_src = sum(len(p["source"]) for p in paragraphs)
    total_tr = sum(len(p["translation"]) for p in paragraphs)
    counts = Counter(f.split(":")[0] for fl in per.values() for f in fl)
    serious = {"missing", "untranslated", "too-short", "meta-text", "repetition", "duplicate", "foreign-script", "truncated"}
    return {
        "paragraphs": len(paragraphs),
        "translated": sum(1 for p in paragraphs if p["translation"].strip()),
        "length_ratio": round(total_tr / total_src, 3) if total_src else 0,
        "flag_counts": dict(counts),
        "serious": sum(v for k, v in counts.items() if k in serious),
        "per_paragraph": {str(k): v for k, v in per.items() if v},
        "disclaimer": "Automated checks find mechanical problems only; they do not guarantee accuracy.",
    }
