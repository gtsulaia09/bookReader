"""Russian speech preparation must change how text is read, never what it says."""
from bookreader.tts.normalize import PronunciationRule, RussianNormalizer, roman_to_int, split_sentences_ru

N = RussianNormalizer()


def test_numbers_become_words():
    assert N("Ему было 42 года.") == "Ему было сорок два года."
    assert "тысяча восемьсот восемьдесят седьмом году" in N("Это было в 1887 году.")
    assert "пятнадцать тысяч семьсот пятьдесят" in N("Цена: 15 750 рублей.")
    assert "третьего марта" in N("Письмо пришло 3 марта.")


def test_centuries_and_chapters():
    assert roman_to_int("XIX") == 19 and roman_to_int("IIII") is None
    assert "девятнадцатом веке" in N("В XIX веке маяки горели на масле.")
    assert N("Глава IV") == "Глава четыре"


def test_abbreviations_and_symbols():
    out = N("Он ушёл, т. е. сбежал; было 5% шансов.")
    assert "то есть" in out and "пять процентов" in out


def test_meaning_preserved_negation_and_order():
    src = "Она не ответила ему, и он не стал ждать."
    assert N(src) == src


def test_user_rules_and_stress():
    n = RussianNormalizer([PronunciationRule("Элинор", "Эл+инор"), PronunciationRule(r"\bзамок\b", "з+амок", True)])
    out = n("Элинор вошла в замок.")
    assert "Эл+инор" in out and "з+амок" in out


def test_latin_words_transliterated():
    out = N("Она сказала: «OK, mister Hallam».")
    assert not any("a" <= c.lower() <= "z" for c in out)
    assert "окей" in out.lower() and "мистер" in out.lower()


def test_long_sentences_split_at_punctuation():
    long = ", ".join(["часть предложения номер один"] * 40) + "."
    parts = split_sentences_ru(long, max_chars=200)
    assert len(parts) > 1 and all(len(p) <= 200 for p in parts)
    assert " ".join(parts).replace(" ,", ",") == long


def test_honorific_abbreviations_are_read_in_full():
    out = N("Карточка с именем г-н Джеймс Юнг; г-жа Юнг жила в г. Нью-Йорке.")
    assert "господин Джеймс" in out and "госпожа Юнг" in out and "город Нью-Йорке" in out
    assert "город" not in N("Это было в 1887 г. Лондон спал.")
