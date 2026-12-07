import pytest

from bookreader.config import AppPaths
from bookreader.storage import Store
from bookreader.web.importer import ImportBlocked, WebImportService
from bookreader.web.render import playwright_available
from bookreader.web.safety import UnsafeURLError, validate_url
from tests.fixtures.make_books import CHAPTERS
from tests.fixtures.sites import serve

TITLES = [t for t, _ in CHAPTERS]


@pytest.fixture(scope="module")
def site():
    srv, base = serve()
    yield base
    srv.shutdown()


@pytest.fixture()
def svc(tmp_path):
    store = Store(AppPaths(tmp_path))
    store.save_settings({"web_min_interval_s": 0.0})
    return WebImportService(store, allow_private=True)


def run(svc, url, **kw):
    iid = svc.create(url, **kw)
    return iid, svc.analyze(iid)


def assert_story(preview, expect_titles=True):
    chs = [c for c in preview["chapters"] if c["selected"]]
    assert len(chs) == len(CHAPTERS), [c["title"] for c in chs]
    for ch, (title, paras) in zip(chs, CHAPTERS):
        text = " ".join(b["text"] for b in ch["blocks"])
        for p in paras:
            assert p[:50] in text, (ch["title"], p[:50])
        assert "Advertisement" not in text and "Buy shoes" not in text
        assert "Great chapter" not in text and "Privacy" not in text
        assert "Next" not in [b["text"] for b in ch["blocks"]]
        if expect_titles:
            assert title.split(":")[0] in ch["title"]


def test_static_toc(svc, site):
    _, p = run(svc, site + "/toc/")
    assert p["page_type"] == "toc"
    assert p["title"] == "The Lighthouse Keeper's Daughter"
    assert p["author"] == "Test Author"
    assert_story(p)
    assert p["summary"]["completeness"] == 1.0


def test_chapter_url_finds_contents_page(svc, site):
    _, p = run(svc, site + "/toc/chapter-2.html")
    assert p["page_type"] == "toc"
    assert_story(p)


def test_next_prev_chain_from_middle(svc, site):
    _, p = run(svc, site + "/chain/read/1002")
    assert p["page_type"] == "chain"
    assert_story(p)


def test_pagination_merged_into_chapters(svc, site):
    _, p = run(svc, site + "/paged/story/ch1")
    assert p["page_type"] == "chain"
    assert_story(p)


def test_single_page_book_split_by_headings(svc, site):
    _, p = run(svc, site + "/single/book.html")
    assert p["page_type"] == "book"
    titles = [c["title"] for c in p["chapters"] if c["selected"]]
    assert titles[-4:] == TITLES


def test_single_page_with_titled_chapters(svc, site):
    from tests.fixtures.sites import TITLED

    _, p = run(svc, site + "/titled/single-page")
    assert p["page_type"] == "book"
    assert p["author"] == "Test Author"  # from the "By …" line
    assert [c["title"] for c in p["chapters"] if c["selected"]] == TITLED
    unselected = [c["title"] for c in p["chapters"] if not c["selected"]]
    assert "Imprint" in unselected and "Colophon" in unselected


def test_nested_sidebar_toc_keeps_chapters_and_sections_in_order(svc, site):
    _, p = run(svc, site + "/mdbook/index.html")
    assert p["page_type"] == "toc"
    titles = [c["title"] for c in p["chapters"]]
    assert len(titles) == 3 * len(CHAPTERS)
    assert titles[:3] == ["0. Prologue", "0.1. Section 1", "0.2. Section 2"]
    assert titles[3].startswith("1. Chapter 1")


def test_plain_title_toc_skips_downloads_and_strips_repeated_text(svc, site):
    _, p = run(svc, site + "/named/")
    assert p["page_type"] == "toc"
    urls = [c["url"] for c in p["chapters"]]
    assert not any(u.endswith((".pdf", ".epub")) or "errata" in u for u in urls)
    assert_story(p, expect_titles=False)
    for c in p["chapters"]:
        assert all("Buy this book" not in b["text"] for b in c["blocks"])
    assert any("repeated" in w for w in p["warnings"])


def test_jsonld_has_part(svc, site):
    _, p = run(svc, site + "/ld/book")
    assert p["page_type"] == "jsonld"
    assert p["author"] == "Test Author"
    assert_story(p)


@pytest.mark.skipif(not playwright_available(), reason="playwright not installed")
def test_javascript_spa(svc, site):
    _, p = run(svc, site + "/spa/read?n=1")
    assert p["page_type"] == "chain"
    assert all("browser" in c["method"] for c in p["chapters"])
    assert_story(p)


@pytest.mark.skipif(not playwright_available(), reason="playwright not installed")
def test_infinite_scroll(svc, site):
    _, p = run(svc, site + "/scroll/reader")
    text = " ".join(b["text"] for b in p["chapters"][0]["blocks"])
    for _, paras in CHAPTERS:
        for para in paras:
            assert para[:40] in text
    assert text.count(CHAPTERS[1][1][0][:40]) == 1  # no duplication from scroll snapshots


def test_corrections_and_commit(svc, site):
    iid, p = run(svc, site + "/toc/")
    svc.update(iid, {"chapters": [{"index": 0, "title": "Пролог-test"}, {"index": 3, "selected": False}],
                     "order": [1, 0, 2, 3]})
    p = svc.get(iid)["preview"]
    assert p["chapters"][1]["title"] == "Пролог-test"
    book_id = svc.commit(iid)
    chs = svc.store.chapters(book_id)
    assert [c["title"] for c in chs][:2] == ["Chapter 1: The Letter", "Пролог-test"]
    assert chs[0]["source_ref"].endswith("/toc/chapter-2.html")
    assert chs[0]["content_hash"]
    book = svc.store.book(book_id)
    assert book["source_kind"] == "web"


def test_empty_chapter_blocks_commit(svc, site):
    iid, _ = run(svc, site + "/toc/")
    svc.update(iid, {"chapters": [{"index": 2, "text": "Too short."}]})
    svc.update(iid, {"add_urls": [site + "/toc/chapter-1.html"]})
    svc.extract_pending(iid)
    p = svc.get(iid)["preview"]
    assert any("[duplicate]" in i for i in p["chapters"][-1]["issues"])
    with pytest.raises(ImportBlocked):
        svc.commit(iid)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://localhost:8080/x", "http://10.0.0.5/", "http://169.254.169.254/latest/meta-data",
    "http://[::1]/", "file:///etc/passwd", "ftp://example.com/", "http://user:pw@example.com/",
    "http://192.168.1.1/", "http://100.64.0.1/", "gopher://example.com",
])
def test_ssrf_blocked(url):
    with pytest.raises(UnsafeURLError):
        validate_url(url)


def test_redirect_to_private_is_blocked(tmp_path, site):
    from bookreader.web.fetch import Fetcher

    store = Store(AppPaths(tmp_path))
    f = Fetcher(store, allow_private=False, respect_robots=False)
    with pytest.raises(UnsafeURLError):
        f.get(site + "/toc/")  # 127.0.0.1 itself is refused without the test override
