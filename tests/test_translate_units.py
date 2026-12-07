"""Chunking and validation: pure logic, no model needed."""
from bookreader.translate.chunking import make_chunks, make_units, split_sentences
from bookreader.translate.llm import parse_json_loose
from bookreader.translate.validate import check_chapter, check_paragraph


def test_split_sentences_respects_abbreviations():
    s = split_sentences('Mr. Hallam came at 6 p.m. to the dock. "Is it Dr. Reed?" she asked. No. It was not.')
    assert s[0].startswith("Mr. Hallam") and "dock." in s[0]
    assert s[1].startswith('"Is it Dr. Reed?"')
    assert s[-1] == "It was not."


def test_long_paragraph_split_only_at_sentence_boundaries():
    sents = [f"Sentence number {i} has a few words in it." for i in range(60)]
    text = " ".join(sents)
    units = make_units([{"id": 7, "source": text}], max_unit_words=50)
    assert len(units) > 1
    assert all(u.paragraph_id == 7 and u.parts == len(units) for u in units)
    assert [u.part for u in units] == list(range(len(units)))
    assert " ".join(u.text for u in units) == text  # nothing lost or reordered
    for u in units:  # every piece ends on a sentence boundary
        assert u.text.endswith(".")


def test_chunks_never_split_paragraphs_and_keep_dialogue_together():
    paras = [{"id": i, "source": "Narration line " * 30} for i in range(3)]
    paras += [{"id": 10 + i, "source": f"“Line {i} of the exchange,” he said, " + "word " * 25} for i in range(4)]
    paras += [{"id": 99, "source": "Closing narration " * 20}]
    chunks = make_chunks(make_units(paras, 400), target_words=100)
    ids = [u.paragraph_id for c in chunks for u in c.units]
    assert ids == [p["id"] for p in paras]  # order preserved, no duplicates
    dialogue_chunks = {i for i, c in enumerate(chunks) for u in c.units if 10 <= u.paragraph_id < 20}
    assert len(dialogue_chunks) <= 2  # exchange stays together within the hard maximum
    assert all(c.words <= 160 or len(c.units) == 1 for c in chunks)


def test_heading_sticks_to_next_paragraph():
    units = make_units([{"id": 1, "source": "Body " * 95}, {"id": 2, "source": "Chapter Two", "kind": "h"},
                        {"id": 3, "source": "Text " * 40}], 400)
    chunks = make_chunks(units, target_words=100)
    for c in chunks:
        if any(u.paragraph_id == 2 for u in c.units):
            assert any(u.paragraph_id == 3 for u in c.units)


SRC = "The keeper climbed the ninety-two steps of the tower, as he had done every night for 23 years."
GOOD = "Смотритель поднялся по девяноста двум ступеням башни, как делал это каждую ночь уже 23 года."


def test_validation_accepts_good_translation():
    assert check_paragraph(SRC, GOOD) == []


def test_validation_flags():
    assert check_paragraph(SRC, "") == ["missing"]
    assert "untranslated" in check_paragraph(SRC, SRC)
    assert "too-short" in check_paragraph(SRC, "Смотритель поднялся.")
    assert "meta-text" in check_paragraph(SRC, "Вот перевод:\n" + GOOD)
    assert "number-changed" in check_paragraph(SRC, GOOD.replace("23", "32"))
    assert "truncated" in check_paragraph(SRC, GOOD.rstrip(".") + " и затем он")
    rep = "Он поднимался по лестнице снова и снова. " * 4
    assert "repetition" in check_paragraph("He climbed the stairs again and again. " * 4, rep)
    assert "foreign-script" in check_paragraph(SRC, GOOD + " 灯台")
    gl = [{"term": "Elinor", "translation": "Элинор"}]
    assert "name:Elinor" in check_paragraph("Elinor waited at the door for her father.", "Элеонора ждала отца у двери.",
                                            glossary=gl)
    assert check_paragraph("Elinor waited at the door for her father.", "Элинор ждала отца у двери.", glossary=gl) == []
    # inflected forms still count as the same name
    assert check_paragraph("He gave it to Thomas at the gate, then left.", "Он отдал это Томасу у ворот и ушёл.",
                           glossary=[{"term": "Thomas", "translation": "Томас"}]) == []


def test_chapter_report_flags_duplicates_and_disclaims():
    paras = [{"id": 1, "source": "First different paragraph about the sea and the light.", "translation": GOOD},
             {"id": 2, "source": "Second paragraph about the storm that came in the night.", "translation": GOOD}]
    rep = check_chapter(paras)
    assert "duplicate" in rep["per_paragraph"]["2"]
    assert rep["serious"] >= 1
    assert "do not guarantee" in rep["disclaimer"]


def test_parse_json_loose():
    assert parse_json_loose('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_loose('Sure! {"a": [1, 2]} hope it helps') == {"a": [1, 2]}


def test_invented_words_are_flagged():
    flags = check_paragraph("She whispered the words her mother used to encourage her with.",
                            "Она прошептала слова, которыми мать обычно окрыпляла её.")
    assert "spelling:окрыпляла" in flags
    assert not [f for f in check_paragraph("The old tower creaked like a ship in the storm.",
                                            "Старая башня заскрипела, точно корабль в шторм.") if f.startswith("spelling")]


def test_reasoning_from_thinking_models_is_stripped():
    from bookreader.translate.llm import strip_reasoning

    assert strip_reasoning("<think>Переведу аккуратно…</think>\n<<1>>\nТекст.") == "<<1>>\nТекст."
    assert strip_reasoning("<think>never finished") == ""
    assert strip_reasoning("Обычный ответ.") == "Обычный ответ."
