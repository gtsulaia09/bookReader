"""Internet Archive adapter against a fake fetcher (no network)."""
import json
from types import SimpleNamespace

import pytest

from bookreader.web.adapters import adapter_for
from bookreader.web.adapters.archive_org import ArchiveOrgAdapter, pick_files
from bookreader.web.fetch import AccessRestricted
from tests.fixtures.make_books import CHAPTERS, build_all

URL = "https://archive.org/details/lighthouse-test/mode/2up?ref=ol"


@pytest.fixture(scope="module")
def books(tmp_path_factory):
    return build_all(tmp_path_factory.mktemp("ia"))


class FakeFetcher:
    max_bytes = 15_000_000

    def __init__(self, metadata, files):
        self.metadata, self.files, self.requested = metadata, files, []

    def get(self, url, allow_binary=False, use_cache=True):
        self.requested.append(url)
        if "/metadata/" in url:
            return SimpleNamespace(body=json.dumps(self.metadata).encode())
        name = url.rsplit("/", 1)[1]
        return SimpleNamespace(body=self.files[name])


def item(files, **meta):
    return {"metadata": {"identifier": "lighthouse-test", "mediatype": "texts", "title": "The Lighthouse Keeper's Daughter",
                         "creator": ["Test Author"], "licenseurl": "https://creativecommons.org/licenses/by/4.0/", **meta},
            "files": files}


def run(fetcher):
    return ArchiveOrgAdapter().discover_book(URL, SimpleNamespace(fetcher=fetcher))


def body_titles(plan):
    return [c.title for c in plan.inline if c.kind != "front"]


def test_detects_item_urls_only():
    assert isinstance(adapter_for(URL), ArchiveOrgAdapter)
    assert adapter_for("https://archive.org/download/x/x.pdf").name == "archive.org"
    assert adapter_for("https://archive.org/search?query=x").name == "generic"


def test_prefers_publisher_files_then_derivatives():
    files = [{"name": "b_djvu.txt", "format": "DjVuTXT", "source": "derivative"},
             {"name": "b.epub", "format": "EPUB", "source": "derivative"},
             {"name": "b.pdf", "format": "Text PDF", "source": "original"},
             {"name": "secret.epub", "format": "EPUB", "source": "original", "private": "true"}]
    assert [f["name"] for f, _, _ in pick_files(files)] == ["b.pdf", "b.epub", "b_djvu.txt"]


def test_imports_the_book_file_with_item_metadata(books):
    files = [{"name": "Lighthouse (2026).pdf", "format": "Text PDF", "source": "original", "size": "1000"},
             {"name": "Lighthouse (2026).epub", "format": "EPUB", "source": "derivative"}]
    f = FakeFetcher(item(files), {"Lighthouse%20%282026%29.pdf": books["pdf"].read_bytes()})
    plan = run(f)
    assert plan.page_type == "adapter" and plan.site_name == "Internet Archive"
    assert plan.author == "Test Author" and plan.url == "https://archive.org/details/lighthouse-test"
    assert len(body_titles(plan)) == len(CHAPTERS)
    assert "publisher's PDF" in plan.method
    assert any("creativecommons" in w for w in plan.warnings)
    assert not any(u.endswith(".epub") for u in f.requested)  # first good file wins


def test_falls_back_when_a_file_has_no_text(books, tmp_path):
    empty = tmp_path / "e.txt"
    empty.write_text("Scanned page.\n")
    files = [{"name": "a.pdf", "format": "Image Container PDF", "source": "original"},
             {"name": "a_djvu.txt", "format": "DjVuTXT", "source": "derivative"},
             {"name": "a.epub", "format": "EPUB", "source": "derivative"}]
    f = FakeFetcher(item(files), {"a.pdf": empty.read_bytes(), "a.epub": books["epub"].read_bytes(),
                                  "a_djvu.txt": books["txt"].read_bytes()})
    plan = run(f)
    assert "EPUB" in plan.method and len(body_titles(plan)) == len(CHAPTERS)
    assert any("almost no text" in w or "could not be read" in w for w in plan.warnings)
    assert any("OCR" in w for w in plan.warnings)  # scanned-text caveat shown


def test_borrow_only_books_are_refused():
    files = [{"name": "b.pdf", "format": "Text PDF", "source": "original", "private": "true"},
             {"name": "b_encrypted.epub", "format": "LCP Encrypted EPUB", "source": "derivative", "private": "true"}]
    with pytest.raises(AccessRestricted, match="DRM"):
        run(FakeFetcher(item(files, **{"access-restricted-item": "true"}), {}))


def test_non_book_items_are_refused():
    with pytest.raises(RuntimeError, match="not a book"):
        run(FakeFetcher(item([], mediatype="audio"), {}))


def test_bylines_and_footnote_marks_are_not_boundary_errors():
    from bookreader.document import Block, ChapterDoc
    from bookreader.web.adapters.validation import validate_chapters

    body = "This essay is long enough to count as a proper section of the report. " * 12
    chs = [ChapterDoc(f"Essay {i}", [Block("p", "by Brad Bigelow"), Block("p", body + "junked like so many of its ilk.97")])
           for i in range(3)]
    chs.append(ChapterDoc("Broken", [Block("p", "and then the text continues " + body + "without an ending because it was cut")]))
    issues = validate_chapters(chs)
    assert not any("[boundary]" in i for iss in issues[:3] for i in iss)
    assert sum("[boundary]" in i for i in issues[3]) == 2  # real breaks are still caught
