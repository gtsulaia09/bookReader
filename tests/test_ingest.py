from pathlib import Path

import pytest

from bookreader.ingest import import_file
from tests.fixtures.make_books import CHAPTERS, build_all

EXPECTED_TITLES = [t for t, _ in CHAPTERS]


@pytest.fixture(scope="module")
def books(tmp_path_factory) -> dict[str, Path]:
    return build_all(tmp_path_factory.mktemp("books"))


def _body_chapters(doc):
    return [c for c in doc.chapters if c.kind != "front"]


@pytest.mark.parametrize("fmt", ["epub", "docx", "pdf", "txt"])
def test_chapters_detected_in_order(books, fmt):
    doc = import_file(books[fmt])
    chs = _body_chapters(doc)
    titles = [c.title for c in chs]
    assert len(chs) == 4, titles
    for got, want in zip(titles, EXPECTED_TITLES):
        assert want.split(":")[0].lower() in got.lower()
    assert chs[0].kind == "prologue"


@pytest.mark.parametrize("fmt", ["epub", "docx", "pdf", "txt"])
def test_paragraphs_preserved(books, fmt):
    doc = import_file(books[fmt])
    chs = _body_chapters(doc)
    for ch, (_, paras) in zip(chs, CHAPTERS):
        got = [b.text for b in ch.blocks if b.kind != "note"]
        assert len(got) == len(paras), (ch.title, got)
        # first words of every paragraph match, whitespace-normalised
        for g, p in zip(got, paras):
            assert " ".join(g.split()[:6]) == " ".join(p.split()[:6])


def test_epub_metadata_cover_footnotes(books):
    doc = import_file(books["epub"])
    assert doc.title == "The Lighthouse Keeper's Daughter"
    assert doc.author == "Test Author"
    assert doc.cover and len(doc.cover) > 1000
    ch1 = _body_chapters(doc)[1]
    text = " ".join(b.text for b in ch1.blocks if b.kind == "p")
    assert "island1" not in text and "island 1" not in text  # noteref stripped
    assert any(b.kind == "note" for b in ch1.blocks)
    # copyright page that was not in the TOC is front matter, not a chapter
    assert doc.chapters[0].kind == "front" or "Copyright" not in doc.chapters[0].title


def test_pdf_removes_running_header_and_page_numbers(books):
    doc = import_file(books["pdf"])
    alltext = "\n".join(b.text for c in doc.chapters for b in c.blocks)
    assert "The Lighthouse Keeper's Daughter" not in alltext
    for c in doc.chapters:
        for b in c.blocks:
            assert not b.text.strip().isdigit()


def test_txt_dehyphenates_and_joins_wrapped_lines(books):
    doc = import_file(books["txt"])
    p = _body_chapters(doc)[1].blocks[0].text
    assert "\n" not in p
    assert p.startswith("The letter arrived on March 3rd")


def test_licence_and_bare_title_page_are_not_narrated(tmp_path):
    from bookreader.config import AppPaths
    from bookreader.document import BookDocument, Block, ChapterDoc, SourceInfo, classify_title
    from bookreader.storage import Store

    assert classify_title("THE FULL PROJECT GUTENBERG™ LICENSE") == "front"
    assert classify_title("The Happy Prince.") == "chapter"
    story = [Block("p", "word " * 300)]
    doc = BookDocument(title="The Happy Prince, and Other Tales", author="Oscar Wilde", chapters=[
        ChapterDoc("The Happy Prince And Other Tales", [Block("p", "By Oscar Wilde")]),
        ChapterDoc("The Happy Prince.", story), ChapterDoc("The Selfish Giant.", story),
        ChapterDoc("THE FULL PROJECT GUTENBERG™ LICENSE", story, kind="front")], source=SourceInfo(kind="epub", uri="test.epub"))
    store = Store(AppPaths(tmp_path))
    bid = store.create_book(doc)
    assert [c["title"] for c in store.chapters(bid, selected_only=True)] == ["The Happy Prince.", "The Selfish Giant."]


def test_gutenberg_end_marker_cuts_licence_from_last_chapter():
    from bookreader.document import BookDocument, Block, ChapterDoc, SourceInfo, strip_distribution_boilerplate

    doc = BookDocument(title="T", author="A", source=SourceInfo(kind="epub", uri="t.epub"), chapters=[
        ChapterDoc("Front", [Block("p", "*** START OF THE PROJECT GUTENBERG EBOOK T ***"), Block("p", "Story begins.")]),
        ChapterDoc("Last", [Block("p", "The end of the story."),
                            Block("p", "*** END OF THE PROJECT GUTENBERG EBOOK T ***"),
                            Block("p", "Updated editions will replace the previous one.")]),
        ChapterDoc("Licence", [Block("p", "START: FULL LICENSE")])])
    strip_distribution_boilerplate(doc)
    assert [b.text for b in doc.chapters[0].blocks] == ["Story begins."]
    assert [b.text for b in doc.chapters[1].blocks] == ["The end of the story."]
    assert doc.chapters[2].kind == "front"
