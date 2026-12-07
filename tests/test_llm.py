"""Real local-model translation (Ollama). Slow: run with `pytest -m llm`. Skipped when Ollama or the model is absent."""
import re

import pytest

from bookreader.translate.engine import TranslationEngine
from bookreader.translate.llm import OllamaBackend
from bookreader.translate.validate import check_chapter

pytestmark = pytest.mark.llm
CYR = re.compile(r"[А-Яа-яЁё]")


@pytest.fixture
def engine(store):
    s = store.settings()
    llm = OllamaBackend(s.ollama_url)
    try:
        names = {m["name"] for m in llm.models()}
    except Exception:  # noqa: BLE001
        pytest.skip("Ollama is not running")
    if s.translation_model not in names:
        pytest.skip(f"{s.translation_model} is not installed")
    yield TranslationEngine(store, llm)
    llm.unload(s.translation_model)


def test_excerpt_translation_is_russian_and_complete(engine, book):
    text = ("The storm had been building since noon.\n\n"
            "“You’ll catch your death out there,” her father said, not looking up from his pipe.\n\n"
            "Eleanor laughed. “Then I’ll catch it with my eyes open.”")
    out = engine.translate_excerpt(book, text)
    paras = out["final"].split("\n\n")
    assert len(paras) == 3
    assert all(CYR.search(p) for p in paras)
    assert "—" in out["final"]  # Russian dialogue dashes, not English quotes
    rep = check_chapter([{"id": i, "source": s, "translation": t}
                         for i, (s, t) in enumerate(zip(text.split("\n\n"), paras))])
    assert rep["serious"] == 0, rep


def test_book_analysis_and_consistent_names_across_chapters(engine, store, book):
    engine.analyze_book(book)
    gl = {g["term"]: g["translation"] for g in store.glossary(book)}
    assert "Eleanor" in gl and CYR.search(gl["Eleanor"])
    chapters = store.chapters(book, selected_only=True)[:3]
    for ch in chapters:
        engine.translate_chapter(ch["id"])
    stem = gl["Eleanor"].lower()[:4]
    mentions = 0
    for ch in chapters:
        row = store.chapter(ch["id"])
        assert row["translation_status"] in ("done", "review"), row["translation_status"]
        assert row["title_ru"] and CYR.search(row["title_ru"])
        for p in store.paragraphs(ch["id"]):
            assert p["translation"].strip() and CYR.search(p["translation"])
            if "Eleanor" in p["source"]:
                mentions += 1
                assert stem in p["translation"].lower(), p["translation"]  # same Russian name everywhere
    assert mentions >= 2
