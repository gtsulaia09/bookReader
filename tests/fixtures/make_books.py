"""Builds the small test book in every supported format.

The story is original text written for this project (no third-party rights).
"""

from __future__ import annotations

from pathlib import Path

TITLE = "The Lighthouse Keeper's Daughter"
AUTHOR = "Test Author"

CHAPTERS: list[tuple[str, list[str]]] = [
    ("Prologue", [
        "Nobody in Port Ellery remembered a winter as cold as the one in 1887. The harbour froze for the first "
        "time in forty-two years, and the fishing boats sat in the ice like toys forgotten in a bath.",
        "It was in that winter that Eleanor Whitby first climbed the lighthouse stairs alone.",
    ]),
    ("Chapter 1: The Letter", [
        "The letter arrived on March 3rd, carried up the hill by Mr. Pruitt, the postman, who complained about "
        "his knees with every step.",
        "“It’s raining cats and dogs down there,” he said, shaking water from his hat. “And "
        "your father’s letter is the only dry thing in my bag.”",
        "“Then I owe you a cup of tea,” Eleanor said.",
        "“You owe me a new pair of knees, Miss Whitby. But tea will do.”",
        "She waited until he had gone before she opened the envelope. Her father wrote in short, careful "
        "sentences, as if every word cost him a shilling. He would be home in twelve days. The ship had lost "
        "a mast near Dr. Hallam’s island, but nobody was hurt. Keep the lamp burning, he wrote. Whatever "
        "happens, keep the lamp burning.",
        "Eleanor read the letter twice, then a third time, looking for whatever he had not said.",
    ]),
    ("Chapter 2: The Storm", [
        "On the ninth night the storm came in from the north-east, and the old tower groaned like a ship.",
        "Eleanor trimmed the wick at midnight and again at two. Biscuit, the keeper’s dog, refused to leave "
        "the kitchen. He had more sense than most people in Port Ellery, her father liked to say.",
        "At a quarter past three she saw the light of a ship, low and close, far closer than any captain "
        "should dare to come.",
        "“Break a leg,” she whispered, which was what her mother used to say before anything frightening, "
        "and she began to turn the great brass handle.",
        "The beam swept across the water: once, twice, a hundred times. Somewhere out in the dark, Captain "
        "Thomas Reed saw it, swore loudly, and turned his ship away from the rocks with 6 minutes to spare.",
    ]),
    ("Chapter 3: Morning", [
        "By morning the sea was flat and grey and innocent, as if it had never threatened anybody.",
        "The ship lay at anchor in the bay. A small boat rowed towards the shore, and in it, wrapped in a "
        "borrowed coat, sat Eleanor’s father.",
        "“You kept it burning,” he said when he reached the top of the stairs.",
        "“You told me to,” said Eleanor. “I’m very good at doing what I’m told, as long as "
        "I agree with it.”",
        "He laughed for the first time in a month, and Biscuit, deciding that the danger had passed, finally "
        "came out of the kitchen.",
    ]),
]


def make_txt(path: Path) -> None:
    parts = [f"{TITLE}\n\nby {AUTHOR}\n"]
    for title, paras in CHAPTERS:
        heading = title.upper().replace(": ", "\n") if title.startswith("Chapter") else title.upper()
        parts.append(heading)
        for p in paras:  # hard-wrap like Gutenberg texts
            words, line, lines = p.split(), "", []
            for w in words:
                if len(line) + len(w) + 1 > 70:
                    lines.append(line)
                    line = w
                else:
                    line = f"{line} {w}".strip()
            lines.append(line)
            parts.append("\n".join(lines))
    path.write_text("\n\n".join(parts) + "\n", encoding="utf-8")


def make_epub(path: Path) -> None:
    from ebooklib import epub
    from PIL import Image, ImageDraw
    import io

    book = epub.EpubBook()
    book.set_identifier("bookreader-test-0001")
    book.set_title(TITLE)
    book.set_language("en")
    book.add_author(AUTHOR)
    img = Image.new("RGB", (600, 900), (24, 48, 72))
    ImageDraw.Draw(img).rectangle((200, 300, 400, 800), fill=(230, 220, 190))
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    book.set_cover("cover.jpg", buf.getvalue())
    items = []
    # a front-matter page that is not in the TOC
    fm = epub.EpubHtml(title="Copyright", file_name="copyright.xhtml", lang="en")
    fm.content = "<html><body><p>Copyright notice for the test book. All rights reserved by nobody.</p></body></html>"
    book.add_item(fm)
    for i, (title, paras) in enumerate(CHAPTERS):
        c = epub.EpubHtml(title=title, file_name=f"ch{i}.xhtml", lang="en")
        body = "".join(f"<p>{p}</p>" for p in paras)
        if i == 1:  # a footnote reference that must not end up in the text
            body = body.replace("Dr. Hallam’s island", 'Dr. Hallam’s island<sup><a epub:type="noteref" href="#n1">1</a></sup>')
            body += '<aside epub:type="footnote" id="n1"><p>An island off the north coast.</p></aside>'
        c.content = f"<html><body><h1>{title}</h1>{body}</body></html>"
        book.add_item(c)
        items.append(c)
    book.toc = tuple(epub.Link(c.file_name, t, f"ch{i}") for i, (c, (t, _)) in enumerate(zip(items, CHAPTERS)))
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", fm, *items]
    epub.write_epub(str(path), book)


def make_docx(path: Path) -> None:
    import docx

    d = docx.Document()
    d.core_properties.title = TITLE
    d.core_properties.author = AUTHOR
    for title, paras in CHAPTERS:
        d.add_heading(title, level=1)
        for p in paras:
            d.add_paragraph(p)
    d.save(str(path))


def make_pdf(path: Path) -> None:
    """Two-pass layout with running header and page numbers, so cleanup is exercised."""
    import pymupdf

    doc = pymupdf.open()
    font_body, font_head = 11, 18
    ttf = "/System/Library/Fonts/Supplemental/Arial.ttf"
    fontargs = {"fontname": "arial", "fontfile": ttf} if Path(ttf).exists() else {}
    measure = pymupdf.Font(fontfile=ttf) if fontargs else pymupdf.Font("helv")
    width, height, margin = 420, 595, 50
    page = None
    y = 0.0
    page_count = 0

    def new_page():
        nonlocal page, y, page_count
        page = doc.new_page(width=width, height=height)
        page_count += 1
        page.insert_text((margin, 30), TITLE, fontsize=8)  # running header
        page.insert_text((width / 2, height - 25), str(page_count), fontsize=8)  # page number
        y = 70

    toc = []
    new_page()
    for title, paras in CHAPTERS:
        if y > 90:
            new_page()
        page.insert_text((margin, y), title, fontsize=font_head, **fontargs)
        toc.append([1, title, page_count])
        y += 34
        for p in paras:
            words = p.split()
            line = ""
            lines = []
            for w in words:
                trial = f"{line} {w}".strip()
                if measure.text_length(trial, fontsize=font_body) > width - 2 * margin - 15:
                    lines.append(line)
                    line = w
                else:
                    line = trial
            lines.append(line)
            for k, ln in enumerate(lines):
                if y > height - 60:
                    new_page()
                page.insert_text((margin + (15 if k == 0 else 0), y), ln, fontsize=font_body, **fontargs)
                y += font_body * 1.35
            y += 6
    doc.set_toc(toc)
    doc.set_metadata({"title": TITLE, "author": AUTHOR})
    doc.save(str(path))


def build_all(out: Path) -> dict[str, Path]:
    out.mkdir(parents=True, exist_ok=True)
    files = {"txt": out / "lighthouse.txt", "epub": out / "lighthouse.epub",
             "docx": out / "lighthouse.docx", "pdf": out / "lighthouse.pdf"}
    make_txt(files["txt"])
    make_epub(files["epub"])
    make_docx(files["docx"])
    make_pdf(files["pdf"])
    return files


if __name__ == "__main__":
    import sys

    print(build_all(Path(sys.argv[1] if len(sys.argv) > 1 else "tests/fixtures/out")))
